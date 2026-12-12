"""The project calls (B§3.3): create, list, read one, rename; read a saved version, save a new one.

A project answer is the list item `{project_id, name, created_from, current_version, updated, worst_label, last_run}`;
the answer for one project adds `versions: [{n, created}]`, oldest first. Every query goes through `engine.scope`, so
another tenant's project answers 404 exactly as an id that never existed. `_examples` is read-only.

A project is created `from: blank` with no version, or `from: example:<name>` with the example's newest six texts as
version 1 (a 400 when there is no such example); the copy is the workspace's own and shares nothing with the example.

A version is `{n, files, form_state, validate, created}` and never changes. A save validates the six texts
(`engine.api.packs.validate_files`): when `ok` it stores version n+1 with the whole answer and moves the project's
`current_version` and `updated` in the same transaction; when not, it answers 200 `{saved: false, validate}`, stores
nothing and leaves its key free. A design over this engine's modes ceiling is not `ok` as served (`with_estimates`,
BUG-B12), so it is not saved; a version read back is served with the ceiling in force, its stored answer unchanged.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import distinct_on, insert

from engine.api import examples
from engine.api.packs import validate_files, with_estimates
from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.tables import pack_version, run
from engine.tables import project as projects
from engine.tenancy import TenantField, TenantQuery, writable

router = APIRouter()

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SOURCE = re.compile(r"blank|import|example:[a-z0-9-]+")
EXAMPLE = "example:"
# A user's project id. An example's project id is its name, `[a-z0-9-]+`; the underscore keeps the two apart.
ID_PREFIX = "p_"
# The largest `form_state`, in bytes of its JSON as web's mock measures it (`json.dumps`).
MAX_FORM_STATE = 256 * 1024
# A version number: a whole number from 1 that fits the column.
VersionNumber = Annotated[int, Path(ge=1, le=2**31 - 1)]


class NewProject(BaseModel):
    tenant: TenantField
    idempotency_key: str = Field(min_length=1, max_length=128)
    name: str
    source: str = Field(alias="from")
    files: dict | None = None


class Rename(BaseModel):
    tenant: TenantField
    name: str


class NewVersion(BaseModel):
    tenant: TenantField
    idempotency_key: str = Field(min_length=1, max_length=128)
    files: Any                                   # the six texts; `validate_files` refuses anything else with a 400
    form_state: dict | None = None


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _bad(path: str, message: str) -> EngineError:
    return EngineError(400, "bad_request", message, [{"file": "request", "path": path, "message": message}])


def _check_name(name: str) -> None:
    if not NAME.fullmatch(name):
        raise _bad("name", "name must be 1 to 64 lower-case letters, digits or '-', starting with a letter or digit")


def _check_source(body: NewProject) -> str | None:
    """The example's name when the project starts from one, else None."""
    if not SOURCE.fullmatch(body.source):
        raise _bad("from", "from must be blank, import or example:<name>")
    if body.source == "import":
        raise _bad("from", "Importing a pack is not available yet: start from blank")
    if body.files is not None:
        raise _bad("files", "files are sent only with from: import")
    return body.source.removeprefix(EXAMPLE) if body.source.startswith(EXAMPLE) else None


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
    """A new project: from blank with no version; from an example with the example's newest six texts as version 1
    when they validate (they did when the example was loaded). A repeated key returns the first answer and creates
    nothing."""
    tenant = writable(body.tenant)
    with _db(request).connect() as connection:
        found = _by_key(connection, tenant, body.idempotency_key)
        if found is not None:
            return _one(connection, tenant, found)
        _check_name(body.name)
        example = _check_source(body)
        files = examples.newest_files(connection, example) if example is not None else None
    if example is not None and files is None:
        raise examples.unknown(example)
    answer = validate_files(files) if files is not None else None
    with _db(request).begin() as connection:
        # Two requests with one key at once: the unique index lets one in; the other reads what it made.
        made = connection.execute(
            insert(projects).values(id=ID_PREFIX + uuid.uuid4().hex, tenant=tenant, name=body.name,
                                    created_from=body.source, idempotency_key=body.idempotency_key)
            .on_conflict_do_nothing(index_elements=[projects.c.tenant, projects.c.idempotency_key],
                                    index_where=projects.c.deleted.is_(None))
            .returning(projects.c.id)).scalar()
        if made is not None and answer is not None and answer["ok"]:
            add_version(connection, tenant, made, files, answer)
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


# Versions.

def _version_by_key(connection: sa.Connection, tenant: str, key: str) -> dict | None:
    """The first answer of a save with this key, under any of the tenant's projects that is not deleted."""
    statement = (sa.select(pack_version.c.n, pack_version.c.validate, pack_version.c.files)
                 .select_from(projects.join(pack_version)).where(pack_version.c.idempotency_key == key))
    row = connection.execute(scoped(statement, tenant)).first()
    return {"n": row.n, "validate": row.validate, "files": row.files} if row is not None else None


def _check_form_state(form_state: dict | None) -> None:
    if form_state is not None and len(json.dumps(form_state).encode()) > MAX_FORM_STATE:
        raise _bad("form_state", f"form_state is over {MAX_FORM_STATE // 1024} kB")


@router.get("/projects/{project}/versions/{n}")
def get_version(project: str, n: VersionNumber, tenant: TenantQuery, request: Request) -> dict:
    statement = (sa.select(pack_version.c.n, pack_version.c.files, pack_version.c.form_state,
                           pack_version.c.validate, pack_version.c.created)
                 .select_from(projects.join(pack_version))
                 .where(projects.c.id == project, pack_version.c.n == n))
    with _db(request).connect() as connection:
        row = get_one(connection, statement, tenant)
    return {"n": row.n, "files": row.files, "form_state": row.form_state,
            "validate": with_estimates(row.validate, row.files, request.app.state.settings),
            "created": _time(row.created)}


@router.post("/projects/{project}/versions", status_code=201)
def save_version(project: str, body: NewVersion, request: Request, response: Response) -> dict:
    """Validate; when ok, save version n+1 (201 `{n, validate}`); when not, 200 `{saved: false, validate}`.

    A repeated key returns the first answer. Saves of one project are taken one at a time (the project row is
    locked), so two at once get n and n+1.
    """
    tenant = writable(body.tenant)
    with _db(request).connect() as connection:
        get_one(connection, sa.select(projects.c.id).where(projects.c.id == project), tenant)
        first = _version_by_key(connection, tenant, body.idempotency_key)
    settings = request.app.state.settings
    if first is not None:
        return {"n": first["n"], "validate": with_estimates(first["validate"], first["files"], settings)}
    _check_form_state(body.form_state)
    answer = validate_files(body.files)
    served = with_estimates(answer, body.files, settings)     # with this engine's modes ceiling (BUG-B12)
    if not served["ok"]:
        response.status_code = 200
        return {"saved": False, "validate": served}
    with _db(request).begin() as connection:
        lock_project(connection, tenant, project)
        first = _version_by_key(connection, tenant, body.idempotency_key)    # a save with this key that just ended
        if first is not None:
            return {"n": first["n"], "validate": with_estimates(first["validate"], first["files"], settings)}
        n = add_version(connection, tenant, project, body.files, answer, form_state=body.form_state,
                        key=body.idempotency_key)
    return {"n": n, "validate": served}


def lock_project(connection: sa.Connection, tenant: str, project_id: str) -> sa.Row:
    """The project's row `{id, current_version}`, locked until the caller's transaction ends, or a 404. Saves of one
    project lock it first, so they are taken one at a time."""
    return get_one(connection, sa.select(projects.c.id, projects.c.current_version)
                   .where(projects.c.id == project_id).with_for_update(), tenant)


def add_version(connection: sa.Connection, tenant: str, project_id: str, files: dict[str, str],
                answer: dict[str, Any], *, form_state: dict | None = None, key: str | None = None) -> int:
    """Save version n+1 of a project in the caller's transaction and return n: the six texts, the whole validate
    answer (`validate_files`, which must be `ok`) and its `worst_label`, `form_state` (SQL NULL when None) and the
    key (None for a version the example loader or a copy of an example writes). The project's `current_version`
    and `updated` (the version's `created`) move with it.

    The caller holds the project: locked with `lock_project`, or created in the same transaction. It checks
    `writable()` itself where a request names the tenant; the example loader writes under `_examples`.
    """
    last = connection.execute(scoped(sa.select(sa.func.max(pack_version.c.n))
                                     .select_from(projects.join(pack_version))
                                     .where(projects.c.id == project_id), tenant)).scalar()
    n = (last or 0) + 1
    created = connection.execute(pack_version.insert().values(
        project_id=project_id, n=n, files=files, validate=answer, worst_label=answer["worst_label"],
        form_state=sa.null() if form_state is None else form_state,
        idempotency_key=key).returning(pack_version.c.created)).scalar_one()
    connection.execute(scoped(sa.update(projects).where(projects.c.id == project_id)
                              .values(current_version=n, updated=created), tenant))
    return n
