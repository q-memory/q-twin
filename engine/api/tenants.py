"""The tenant calls (B§3.8): usage, deleting a project, and deleting a workspace.

Usage is read from the tables only, in three aggregate queries whatever the tenant holds: web asks for it once a
minute. Every query goes through `engine.scope`, so another tenant's rows never reach the numbers, and a deleted
project counts for nothing.
"""
from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, Query, Request, Response

from engine import deletion
from engine.errors import EngineError
from engine.scope import scoped
from engine.storage import Storage
from engine.tables import job, pack_version, run
from engine.tables import project as projects
from engine.tenancy import TenantPath, writable

router = APIRouter()

DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _bad(path: str, message: str) -> EngineError:
    return EngineError(400, "bad_request", message, [{"file": "request", "path": path, "message": message}])


def _day(value: str | None, path: str) -> date | None:
    """A UTC day written YYYY-MM-DD, or a 400 naming the parameter."""
    if value is None:
        return None
    try:
        if DAY.fullmatch(value):
            return date.fromisoformat(value)
    except ValueError:
        pass
    raise _bad(path, f"{path} must be a date written YYYY-MM-DD")


def _version_bytes() -> sa.ColumnElement:
    """The bytes of one saved version: its six texts in UTF-8, and its form state as PostgreSQL writes its JSON."""
    texts = sa.func.jsonb_each_text(pack_version.c.files).table_valued("value").alias("text")
    files = sa.select(sa.func.coalesce(sa.func.sum(sa.func.octet_length(texts.c.value)), 0)).scalar_subquery()
    # No form state is SQL NULL or JSON null (what the column stores for None); either way it holds no bytes.
    saved = sa.func.nullif(pack_version.c.form_state, sa.text("'null'::jsonb"))
    form_state = sa.func.coalesce(sa.func.octet_length(sa.cast(saved, sa.Text)), 0)
    return files + form_state


def _projects(connection: sa.Connection, tenant: str) -> list[sa.Row]:
    """The tenant's projects, oldest first, each with the bytes of its saved versions."""
    stored = sa.func.coalesce(sa.func.sum(_version_bytes()), 0).label("stored")
    statement = (sa.select(projects.c.id, stored).select_from(projects.outerjoin(pack_version))
                 .group_by(projects.c.id).order_by(projects.c.created, projects.c.id))
    return connection.execute(scoped(statement, tenant)).all()


def _run_bytes(connection: sa.Connection, tenant: str) -> dict[str, int]:
    """The bytes of each project's runs, from the run index."""
    statement = (sa.select(run.c.project, sa.func.sum(run.c.bytes).label("stored"))
                 .select_from(run.join(projects, run.c.project == projects.c.id)).group_by(run.c.project))
    return {row.project: int(row.stored) for row in connection.execute(scoped(statement, tenant))}


def _jobs(connection: sa.Connection, tenant: str, start: date | None, end: date | None) -> dict[str, tuple[int, int]]:
    """For each project, the jobs that started between the two days (both included) and their run time."""
    statement = (sa.select(job.c.project, sa.func.count().label("runs"),
                           sa.func.coalesce(sa.func.sum(job.c.run_s), 0).label("run_s"))
                 .select_from(job.join(projects, job.c.project == projects.c.id))
                 .where(job.c.started.is_not(None)).group_by(job.c.project))
    if start is not None:
        statement = statement.where(job.c.started >= datetime.combine(start, time(), UTC))
    if end is not None:
        statement = statement.where(job.c.started < datetime.combine(end + timedelta(days=1), time(), UTC))
    return {row.project: (int(row.runs), int(row.run_s)) for row in connection.execute(scoped(statement, tenant))}


@router.get("/tenants/{tenant}/usage")
def usage(tenant: TenantPath, request: Request,
          start: Annotated[str | None, Query(alias="from")] = None,
          end: Annotated[str | None, Query(alias="to")] = None) -> dict:
    """Runs and run time between `from` and `to` (UTC days, both included; all time when left out), and the bytes
    the tenant stores now, whatever the dates say."""
    first, last = _day(start, "from"), _day(end, "to")
    if first is not None and last is not None and last < first:
        raise _bad("to", "to must not be before from")
    with request.app.state.db.connect() as connection:
        owned = _projects(connection, tenant)
        run_bytes = _run_bytes(connection, tenant)
        jobs = _jobs(connection, tenant, first, last)
    rows = []
    for row in owned:
        runs, run_s = jobs.get(row.id, (0, 0))
        rows.append({"project": row.id, "runs": runs, "run_s": run_s,
                     "storage_bytes": int(row.stored) + run_bytes.get(row.id, 0)})
    return {"runs": sum(r["runs"] for r in rows), "run_s": sum(r["run_s"] for r in rows),
            "storage_bytes": sum(r["storage_bytes"] for r in rows), "by_project": rows}


@router.delete("/tenants/{tenant}/projects/{project}", status_code=204)
def delete_project(tenant: TenantPath, project: str, request: Request) -> Response:
    """204 when the project is deleted; 404 when it is gone already (web counts that as done) or is another
    tenant's. The examples are read-only: 400, and nothing is removed."""
    deletion.delete_project(request.app.state.db, Storage.from_settings(request.app.state.settings),
                            writable(tenant), project)
    return Response(status_code=204)


@router.delete("/tenants/{tenant}", status_code=204)
def delete_tenant(tenant: TenantPath, request: Request) -> Response:
    """204 when everything of the workspace is deleted, and again when nothing of it is left: safe to repeat. The
    examples are read-only: 400, and nothing is removed (D-B-10, open)."""
    deletion.delete_tenant(request.app.state.db, Storage.from_settings(request.app.state.settings), writable(tenant))
    return Response(status_code=204)
