"""The project calls (B§3.3): create, list, read one, rename.

A project answer is the list item `{project_id, name, created_from, current_version, updated, worst_label, last_run}`;
the answer for one project adds `versions: [{n, created}]`, oldest first. Every query goes through `engine.scope`, so
another tenant's project answers 404 exactly as an id that never existed. `_examples` is read-only.
"""
from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import distinct_on, insert

from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.tables import pack_version, run
from engine.tables import project as projects
from engine.tenancy import TenantField, TenantQuery, writable

router = APIRouter()

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SOURCE = re.compile(r"blank|import|example:[a-z0-9-]+")
# A user's project id. An example's project id is its name, `[a-z0-9-]+`; the underscore keeps the two apart.
ID_PREFIX = "p_"


class NewProject(BaseModel):
    tenant: TenantField
    idempotency_key: str = Field(min_length=1, max_length=128)
    name: str
    source: str = Field(alias="from")
    files: dict | None = None


class Rename(BaseModel):
    tenant: TenantField
    name: str


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _bad(path: str, message: str) -> EngineError:
    return EngineError(400, "bad_request", message, [{"file": "request", "path": path, "message": message}])


def _check_name(name: str) -> None:
    if not NAME.fullmatch(name):
        raise _bad("name", "name must be 1 to 64 lower-case letters, digits or '-', starting with a letter or digit")


def _check_source(body: NewProject) -> None:
    if not SOURCE.fullmatch(body.source):
        raise _bad("from", "from must be blank, import or example:<name>")
    if body.source == "import":
        raise _bad("from", "Importing a pack is not available yet: start from blank")
    if body.source != "blank":
        raise _bad("from", "Starting from an example is not available yet: start from blank")
    if body.files is not None:
        raise _bad("files", "files are sent only with from: import")


def _summaries() -> sa.Select:
    """The list item's columns; the current version's label comes from its saved version."""
    current = sa.and_(pack_version.c.project_id == projects.c.id, pack_version.c.n == projects.c.current_version)
    return (sa.select(projects.c.id, projects.c.name, projects.c.created_from, projects.c.current_version,
                      projects.c.updated, pack_version.c.worst_label)
            .select_from(projects.outerjoin(pack_version, current)))


def _last_runs(connection: sa.Connection, tenant: str, ids: list[str]) -> dict[str, str]:
    """The newest run id of each project, by `created`."""
    if not ids:
        return {}
    statement = (sa.select(run.c.project, run.c.run_id).where(run.c.project.in_(ids)).ext(distinct_on(run.c.project))
                 .order_by(run.c.project, run.c.created.desc(), run.c.run_id.desc()))
    return {row.project: row.run_id for row in connection.execute(scoped(statement, tenant))}


def _item(row: sa.Row, last_run: str | None) -> dict:
    return {"project_id": row.id, "name": row.name, "created_from": row.created_from,
            "current_version": row.current_version, "updated": _time(row.updated),
            "worst_label": row.worst_label, "last_run": last_run}


def _one(connection: sa.Connection, tenant: str, project_id: str) -> dict:
    """The project answer, or a 404 for an id that is not the tenant's."""
    row = get_one(connection, _summaries().where(projects.c.id == project_id), tenant)
    versions = connection.execute(scoped(
        sa.select(pack_version.c.n, pack_version.c.created).select_from(projects.join(pack_version))
        .where(projects.c.id == project_id).order_by(pack_version.c.n), tenant))
    return {**_item(row, _last_runs(connection, tenant, [row.id]).get(row.id)),
            "versions": [{"n": v.n, "created": _time(v.created)} for v in versions]}


def _by_key(connection: sa.Connection, tenant: str, key: str) -> str | None:
    """The project created with this key and not deleted, if any."""
    statement = sa.select(projects.c.id).where(projects.c.idempotency_key == key)
    return connection.execute(scoped(statement, tenant)).scalar()


def _db(request: Request) -> sa.Engine:
    return request.app.state.db


@router.get("/projects")
def list_projects(tenant: TenantQuery, request: Request) -> list[dict]:
    """The tenant's projects, newest first by `updated`."""
    with _db(request).connect() as connection:
        rows = connection.execute(scoped(_summaries().order_by(projects.c.updated.desc(), projects.c.id.desc()),
                                         tenant)).all()
        last = _last_runs(connection, tenant, [row.id for row in rows])
    return [_item(row, last.get(row.id)) for row in rows]


@router.post("/projects", status_code=201)
def create_project(body: NewProject, request: Request) -> dict:
    """A new project with no version. A repeated key returns the first answer and creates nothing."""
    tenant = writable(body.tenant)
    with _db(request).connect() as connection:
        found = _by_key(connection, tenant, body.idempotency_key)
        if found is not None:
            return _one(connection, tenant, found)
    _check_name(body.name)
    _check_source(body)
    with _db(request).begin() as connection:
        # Two requests with one key at once: the unique index lets one in; the other reads what it made.
        made = connection.execute(
            insert(projects).values(id=ID_PREFIX + uuid.uuid4().hex, tenant=tenant, name=body.name,
                                    created_from=body.source, idempotency_key=body.idempotency_key)
            .on_conflict_do_nothing(index_elements=[projects.c.tenant, projects.c.idempotency_key],
                                    index_where=projects.c.deleted.is_(None))
            .returning(projects.c.id)).scalar()
        return _one(connection, tenant, made or _by_key(connection, tenant, body.idempotency_key))


@router.get("/projects/{project}")
def get_project(project: str, tenant: TenantQuery, request: Request) -> dict:
    with _db(request).connect() as connection:
        return _one(connection, tenant, project)


@router.patch("/projects/{project}")
def rename_project(project: str, body: Rename, request: Request) -> dict:
    """A new name; `updated` moves, so the project goes to the top of the list."""
    tenant = writable(body.tenant)
    _check_name(body.name)
    with _db(request).begin() as connection:
        renamed = connection.execute(scoped(
            sa.update(projects).where(projects.c.id == project).values(name=body.name, updated=sa.func.now()),
            tenant))
        if renamed.rowcount == 0:
            raise EngineError(404, "not_found", "Not found")
        return _one(connection, tenant, project)
