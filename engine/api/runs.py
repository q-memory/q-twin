"""The run calls (B§3.5): list runs, read one run, stream one of its files.

The list is read from the run index (`run` joined to `project`, J-07) and opens no file: each item is the header
the index holds (`run.attributes`), newest first by the index's `created`. One run is read from its folder, as the
study wrote it (`engine.readers.read_run`); the engine computes no verdict. A run is found only through the index,
under the tenant and the project given, and a deleted project's runs are left out (`engine.scope`): another
tenant's run, a run of another project and a run of a deleted project answer 404 exactly as one that never
existed. A file is served only when its name is of the contract's pattern and is in the run's `files`; it is opened
with no link followed and streamed.
"""
from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, BinaryIO

import sqlalchemy as sa
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from engine import readers, run_index
from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.storage import RUN_FILE, Storage
from engine.tables import project as projects
from engine.tables import run
from engine.tenancy import TenantQuery

router = APIRouter()

CHUNK = 64 * 1024
#: The one study whose run carries `compare` (B§3.5).
COMPARING_STUDY = "S-8"

ProjectQuery = Annotated[str, Query()]


def _indexed() -> sa.Select:
    """The index's rows of projects that are not deleted (`scoped` leaves deleted projects out)."""
    return (sa.select(run.c.run_id, run.c.project, run.c.study, run.c.pack_version, run.c.attributes)
            .select_from(run.join(projects, run.c.project == projects.c.id)))


def _header(row: sa.Row) -> dict[str, Any]:
    """The run header as indexed. `pack_version` is the engine's version number from the index (the job's), which
    a study run from the command line does not know; a row rebuilt with no version keeps the header's."""
    head = dict(row.attributes)
    if row.pack_version >= 1:
        head["pack_version"] = row.pack_version
    return head


def _find(request: Request, tenant: str, project: str, run_id: str) -> tuple[sa.Row, Storage, Path]:
    """The index row and the run folder of a run of this project of this tenant, or a 404."""
    with request.app.state.db.connect() as connection:
        row = get_one(connection, _indexed().where(run.c.run_id == run_id, run.c.project == project), tenant)
    storage = Storage.from_settings(request.app.state.settings)
    try:
        folder = storage.run_dir(tenant, row.project, run_index.study_folder(row.study), row.run_id)
    except (EngineError, LookupError):
        raise readers.not_found() from None
    entry = storage.entries(folder.parent).get(folder.name)
    if entry is None or not stat.S_ISDIR(entry.st_mode):
        raise readers.not_found()
    return row, storage, folder


@router.get("/runs")
def list_runs(tenant: TenantQuery, request: Request, project: str | None = None, study: str | None = None,
              corner: str | None = None) -> list[dict]:
    """Run headers, newest first; `project`, `study` (`S-2`) and `corner` filter them."""
    statement = _indexed()
    for column, value in ((run.c.project, project), (run.c.study, study), (run.c.corner, corner)):
        if value is not None:
            statement = statement.where(column == value)
    statement = statement.order_by(run.c.created.desc(), run.c.run_id.desc())
    with request.app.state.db.connect() as connection:
        rows = connection.execute(scoped(statement, tenant)).all()
    return [_header(row) for row in rows]


@router.get("/runs/{run_id}")
def get_run(run_id: str, tenant: TenantQuery, project: ProjectQuery, request: Request) -> dict:
    """`{attributes, gates, summary, compare, files, report_md}` as the study wrote them; `compare` only for S-8."""
    row, storage, folder = _find(request, tenant, project, run_id)
    answer = readers.read_run(storage, folder)
    answer["attributes"] = _header(row)
    if row.study != COMPARING_STUDY:
        answer["compare"] = None
    return answer


@router.get("/runs/{run_id}/files/{name}")
def get_run_file(run_id: str, name: str, tenant: TenantQuery, project: ProjectQuery,
                 request: Request) -> StreamingResponse:
    """The file's bytes, with the content type its name gives."""
    if not RUN_FILE.fullmatch(name):
        raise readers.not_found()
    _, storage, folder = _find(request, tenant, project, run_id)
    if name not in {item["name"] for item in readers.list_files(storage, folder)}:
        raise readers.not_found()
    handle = readers.open_file(storage, folder, name)
    size = os.fstat(handle.fileno()).st_size
    return StreamingResponse(_chunks(handle, size), media_type=readers.content_type(name),
                             headers={"Content-Length": str(size)})


def _chunks(handle: BinaryIO, size: int) -> Iterator[bytes]:
    """At most `size` bytes of an open file, a chunk at a time; the file is closed at the end."""
    with handle:
        left = size
        while left > 0:
            chunk = handle.read(min(CHUNK, left))
            if not chunk:
                break
            left -= len(chunk)
            yield chunk
