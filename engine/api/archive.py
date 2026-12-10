"""The project archive (B§3.8, U-02): `GET /v1/tenants/{tenant}/projects/{project}/archive`, a `.zip` of a
project's pack versions and runs. Web copies it unchanged into the account export.

    <folder>/                       the project's name; its id when the name is not a safe folder name
      v<n>/README.md design.yaml pdk.yaml profile.yaml bench.yaml gates.yaml        each saved version
      runs/<run_id>/report.md results.h5 results.csv fig_*.svg run.log              each indexed run, as it has them

Streamed: the zip is written to a sink that is never seeked (so each entry carries a data descriptor), and what the
sink holds is handed on after each chunk of at most `CHUNK` bytes. One version's texts are read from the database at
a time and one file at a time from disk; nothing holds the whole archive.

What goes in is found as the run calls find it (J-08). The project is looked up under the tenant through
`engine.scope` before the first byte: another tenant's project, a deleted one and an unknown id answer 404 with the
never-existed body. `_examples` is read like any tenant. The runs come from the run index (`runs._indexed`, which
joins `project`), each folder is built by `Storage.run_dir`, each file is listed by `readers.list_files` and opened
by `readers.open_file` or `readers.open_report`, with no link followed. A run whose folder is gone or is a link, and a
file that cannot be opened safely, are left out and logged with ids only. Every name in the zip is built from the
project's safe folder name, a version number, a run id `Storage.run_dir` accepted, and the contract's file names.
"""
from __future__ import annotations

import os
import re
import stat
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from engine import readers, run_index
from engine.api.runs import _indexed
from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.storage import Storage
from engine.tables import pack_version, run
from engine.tables import project as projects
from engine.tenancy import TenantPath
from qmemory_sim.packs import TEXT_FILES

router = APIRouter()
log = structlog.get_logger("engine.archive")

CHUNK = 64 * 1024
#: A project name as `POST /v1/projects` takes it (K-06); any other name gives the project id as the folder.
FOLDER = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_DIR_MODE = 0o40755
_FILE_MODE = 0o100644


@dataclass(frozen=True)
class Entry:
    """One file of the zip: `data` in memory (a version's text), or an open `handle` streamed and closed, cut at
    `size` (by default its size when opened)."""

    name: str
    when: datetime
    data: bytes | None = None
    handle: BinaryIO | None = None
    size: int | None = None


class _Sink:
    """A write-only stream that is never seeked; `take` hands on what was written since the last call."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._at = 0

    def write(self, data: bytes) -> int:
        self._parts.append(bytes(data))
        self._at += len(data)
        return len(data)

    def tell(self) -> int:
        return self._at

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


def _info(name: str, when: datetime, mode: int) -> zipfile.ZipInfo:
    at = when.astimezone(UTC)
    info = zipfile.ZipInfo(name, (max(at.year, 1980), at.month, at.day, at.hour, at.minute, at.second))
    info.external_attr = mode << 16
    if name.endswith("/"):
        info.external_attr |= 0x10  # the MS-DOS folder flag
        info.CRC = info.compress_size = info.file_size = 0
    else:
        info.compress_type = zipfile.ZIP_DEFLATED
    return info


def zip_stream(folder: str, when: datetime, entries: Iterable[Entry]) -> Iterator[bytes]:
    """The zip of `<folder>/` and the entries, a piece at a time."""
    sink = _Sink()
    with zipfile.ZipFile(sink, "w") as z:
        z.mkdir(_info(f"{folder}/", when, _DIR_MODE))
        for entry in entries:
            yield from _write(z, sink, entry)
    if tail := sink.take():
        yield tail


def _write(z: zipfile.ZipFile, sink: _Sink, entry: Entry) -> Iterator[bytes]:
    info = _info(entry.name, entry.when, _FILE_MODE)
    if entry.handle is None:
        data = entry.data or b""
        info.file_size = len(data)
        with z.open(info, "w") as out:
            for start in range(0, len(data), CHUNK):
                out.write(data[start:start + CHUNK])
                if part := sink.take():
                    yield part
    else:
        with entry.handle as handle:
            left = info.file_size = os.fstat(handle.fileno()).st_size if entry.size is None else entry.size
            with z.open(info, "w") as out:
                while left > 0:
                    chunk = handle.read(min(CHUNK, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                    out.write(chunk)
                    if part := sink.take():
                        yield part
    if part := sink.take():
        yield part


def _version_entries(db: sa.Engine, tenant: str, project_id: str, folder: str,
                     versions: list[sa.Row]) -> Iterator[Entry]:
    """The six texts of each version, read one version at a time. A project deleted meanwhile gives no more."""
    for version in versions:
        with db.connect() as connection:
            files = connection.execute(scoped(
                sa.select(pack_version.c.files).select_from(projects.join(pack_version))
                .where(projects.c.id == project_id, pack_version.c.n == version.n), tenant)).scalar()
        if not isinstance(files, dict):
            continue
        for key, name in TEXT_FILES.items():
            if isinstance(files.get(key), str):
                yield Entry(f"{folder}/v{version.n}/{name}", version.created, data=files[key].encode("utf-8"))


def _opened(open_it: Callable[[], BinaryIO | None], tenant: str, row: sa.Row, name: str) -> BinaryIO | None:
    try:
        return open_it()
    except (EngineError, OSError):
        log.warning("archive_file_left_out", tenant=tenant, project=row.project, run_id=row.run_id, name=name)
        return None


def _run_entries(storage: Storage, tenant: str, folder: str, row: sa.Row) -> Iterator[Entry]:
    """`report.md` and the run's files, as the run's folder holds them; nothing when the folder is not safe."""
    try:
        run_dir = storage.run_dir(tenant, row.project, run_index.study_folder(row.study), row.run_id)
        found = storage.entries(run_dir.parent).get(run_dir.name)
        if found is None or not stat.S_ISDIR(found.st_mode):
            raise readers.not_found()
        names = [item["name"] for item in readers.list_files(storage, run_dir)]
    except (EngineError, LookupError, OSError):
        log.warning("archive_run_left_out", tenant=tenant, project=row.project, run_id=row.run_id)
        return
    base = f"{folder}/runs/{run_dir.name}"
    report = _opened(lambda: readers.open_report(storage, run_dir), tenant, row, "report.md")
    if report is not None:
        yield Entry(f"{base}/report.md", row.created, handle=report)
    for name in names:
        handle = _opened(lambda name=name: readers.open_file(storage, run_dir, name), tenant, row, name)
        if handle is not None:
            yield Entry(f"{base}/{name}", row.created, handle=handle)


def build(db: sa.Engine, storage: Storage, tenant: str, project_id: str) -> tuple[str, Iterator[bytes]]:
    """The folder name and the zip's pieces; a 404 before any byte when the project is not the tenant's."""
    with db.connect() as connection:
        found = get_one(connection, sa.select(projects.c.id, projects.c.name, projects.c.created)
                        .where(projects.c.id == project_id), tenant)
        versions = connection.execute(scoped(
            sa.select(pack_version.c.n, pack_version.c.created).select_from(projects.join(pack_version))
            .where(projects.c.id == found.id).order_by(pack_version.c.n), tenant)).all()
        indexed = connection.execute(scoped(
            _indexed().add_columns(run.c.created).where(run.c.project == found.id)
            .order_by(run.c.created, run.c.run_id), tenant)).all()
    folder = found.name if FOLDER.fullmatch(found.name) else found.id

    def entries() -> Iterator[Entry]:
        yield from _version_entries(db, tenant, found.id, folder, versions)
        for row in indexed:
            yield from _run_entries(storage, tenant, folder, row)

    return folder, zip_stream(folder, found.created, entries())


@router.get("/tenants/{tenant}/projects/{project}/archive")
def project_archive(tenant: TenantPath, project: str, request: Request) -> StreamingResponse:
    """The project's `.zip`, streamed."""
    folder, pieces = build(request.app.state.db, Storage.from_settings(request.app.state.settings), tenant, project)
    return StreamingResponse(pieces, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{folder}.zip"'})
