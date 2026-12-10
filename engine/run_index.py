"""Run ids and the run index (B§3.5, B§5, J-07).

The run id
    The worker chooses it just before the study starts and passes it as `--run-id`, which names the run folder
    `tenants/<tenant>/projects/<project>/results/s<N>/<run id>/`. Its form is the one the studies always used
    (spec §10.3): `<minute, UTC>_s<N>_<project name>_<corner>`, e.g. `2026-12-10T09-00_s2_chip_nominal`; a second
    run that would get the same id gains `-2`, `-3` … (`2026-12-10T09-00_s2_chip_nominal-2`). It is unique within
    the tenant: no row of the index, no run id a job holds and no folder of the project's study already has it.
    It is one safe path segment (`engine.storage.valid_id`), so it is safe in a URL path too.

    The id is written on the job (`job.run_id`) while it runs, so two workers never choose the same one; a job
    that does not end `done` loses it again. Ids are chosen and the index written under one advisory lock per
    tenant, held to the end of the caller's transaction.

`corner: all`
    One job and one run (J-10): the study runs the three corners and joins them into one run folder whose corner
    is `all` (`studies/_run.py` `run_all`), named by the job's run id, which ends in `_all`. Its gate rows name
    each corner, or `all` for a value that holds at every corner. It is indexed as one run of corner `all`.

The index
    `index_run` writes the `run` rows of a job ending `done`, in the transaction that ends it, so the run is
    readable from that moment: the columns of B§5, `bytes` (the run folder's total, for usage) and `attributes`
    (the root attributes of `results.h5` as `engine.readers.read_header` gives them: the run header, so listing
    runs opens no file). The files remain the record: `rebuild` writes a tenant's index again from its folders.
"""
from __future__ import annotations

import itertools
import math
import re
import stat
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert

from engine import readers
from engine.errors import EngineError
from engine.scope import scoped
from engine.storage import Storage, valid_id
from engine.tables import job, project, run
from engine.tenancy import valid_tenant

#: The key of the advisory lock, per tenant, on choosing run ids and writing the index ("qtru").
RUN_LOCK = 0x7174_7275
#: The pack version a rebuilt run gets when no job names it any more and its header gives none (the column is
#: required).
UNKNOWN_VERSION = 0

_STUDY = re.compile(r"S-(0|[1-9][0-9]{0,3})")
_STUDY_FOLDER = re.compile(r"s[0-9]+")
# The text columns of `run` and their widths; the whole value stays in `attributes`.
_TEXT = {"verdict": 16, "evidence_label": 32, "source_id": 128, "source_version": 128, "source_commit": 64,
         "calibration_method": 64}

log = structlog.get_logger("engine.run_index")


def study_folder(study: str) -> str:
    """`S-N` → `sN`, the study's folder under a project's results and its module's name."""
    found = _STUDY.fullmatch(study)
    if not found:
        raise LookupError(f"no study {study!r}")
    return f"s{found[1]}"


def run_names(run_id: str, corner: str) -> list[str]:
    """The run folders a job's study writes under the job's run id: the id itself, for every corner `all`
    included (J-10)."""
    return [run_id]


def held_names(run_id: str, corner: str) -> set[str]:
    """Every name a job's run id keeps from others: its own."""
    return {run_id}


def lock(connection: sa.Connection, tenant: str) -> None:
    """The tenant's run lock, held until the transaction ends."""
    connection.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.cast(RUN_LOCK, sa.Integer),
                                                               sa.func.hashtext(valid_tenant(tenant)))))


def run_clock(connection: sa.Connection) -> datetime:
    """The database's clock in UTC: one clock for every worker."""
    return connection.execute(sa.select(sa.func.now())).scalar_one().astimezone(UTC)


# --------------------------------------------------------------------------- the run id


def choose_run_id(connection: sa.Connection, storage: Storage, *, tenant: str, project: str, study: str,
                  corner: str, name: str, now: datetime) -> str:
    """The run id for a run of `study` at `corner` on the project `project` (named `name`) starting at `now`.

    Taken are the ids in the tenant's index, every name a job of the tenant holds, and the folders in the
    project's study folder. Call it under `lock`, and write the id on the job in the same transaction.
    """
    folder = study_folder(study)
    base = f"{now.astimezone(UTC):%Y-%m-%dT%H-%M}_{folder}_{name}_"
    taken = set(connection.execute(scoped(
        sa.select(run.c.run_id).where(run.c.run_id.startswith(base, autoescape=True)), tenant)).scalars())
    for held in connection.execute(scoped(
            sa.select(job.c.run_id, job.c.corner).where(job.c.run_id.startswith(base, autoescape=True)), tenant)):
        taken |= held_names(held.run_id, held.corner)
    taken |= {entry for entry in storage.entries(storage.results_dir(tenant, project, folder))
              if entry.startswith(base)}
    for again in itertools.count(1):
        run_id = f"{base}{corner}" + (f"-{again}" if again > 1 else "")
        if not held_names(run_id, corner) & taken:
            return valid_id(run_id, "run_id")
    raise AssertionError("unreachable")


def reserve(connection: sa.Connection, storage: Storage, claimed: sa.Row, name: str) -> str | None:
    """Choose the run id of a claimed job and write it on the job, in the caller's transaction. None when the job
    is no longer running under its worker (another party ended it)."""
    lock(connection, claimed.tenant)
    run_id = choose_run_id(connection, storage, tenant=claimed.tenant, project=claimed.project, study=claimed.study,
                           corner=claimed.corner, name=name, now=run_clock(connection))
    held = connection.execute(scoped(
        job.update().where(job.c.id == claimed.id, job.c.state == "running", job.c.worker_id == claimed.worker_id)
        .values(run_id=run_id), claimed.tenant).returning(job.c.id)).first()
    return run_id if held is not None else None


def run_folders(storage: Storage, tenant: str, project_id: str, study: str, run_id: str, corner: str) -> list[Path]:
    """The run folders of a job's run id, as storage builds them (they may not exist)."""
    folder = study_folder(study)
    return [storage.run_dir(tenant, project_id, folder, each) for each in run_names(run_id, corner)]


# --------------------------------------------------------------------------- the index


def index_run(storage: Storage, connection: sa.Connection, claimed: sa.Row, run_dirs: list[Path]) -> str | None:
    """Write the `run` row of each run folder of a job ending `done` (one; a list for the worker's hook) and return
    the run id the job takes (the first folder's), or None when there is none. Call it in the transaction that
    sets the job `done`."""
    if not run_dirs:
        return None
    lock(connection, claimed.tenant)
    for run_dir in run_dirs:
        _upsert(connection, _row(storage, run_dir, job_id=claimed.id, study=claimed.study,
                                 pack_version=claimed.pack_version, created=sa.func.now()))
    return run_dirs[0].name


def rebuild(db: sa.Engine, storage: Storage, tenant: str) -> list[str]:
    """Write the tenant's run index again from its run folders, in one transaction; the run ids indexed, sorted.

    Read: every run folder of every project of the tenant that is not deleted. Skipped: a folder whose name is
    not a run id of its study folder, a link, a run the study did not finish (no `results.h5` or no `report.md`,
    or a `state` other than `done`), a results file that cannot be read, and the folders of a job still queued
    or running. A run's job, pack version and `created` (the job's `finished`) come from the `done` job that
    holds its id; with none, the job is null, and the version and `created` are the header's own (else
    `UNKNOWN_VERSION`, and the minute in the run id).
    Rows whose folder is gone are removed. Another tenant's rows and folders are never read.
    """
    tenant = valid_tenant(tenant)
    with db.begin() as connection:
        lock(connection, tenant)
        projects = sorted(connection.execute(scoped(sa.select(project.c.id), tenant)).scalars())
        jobs = connection.execute(scoped(
            sa.select(job.c.id, job.c.run_id, job.c.state, job.c.corner, job.c.pack_version, job.c.finished)
            .where(job.c.run_id.is_not(None)), tenant)).all()
        busy = {held for each in jobs if each.state in ("queued", "running")
                for held in held_names(each.run_id, each.corner)}
        owner = _owners(each for each in jobs if each.state == "done")
        rows: dict[str, dict[str, Any]] = {}
        for project_id in projects:
            for run_dir in _run_folders(storage, tenant, project_id):
                if run_dir.name in busy:
                    continue
                if run_dir.name in rows:
                    log.warning("run_id_twice", tenant=tenant, run_id=run_dir.name)
                    continue
                found = owner.get(run_dir.name)
                try:
                    if not readers.finished(storage, run_dir):
                        continue
                    row = _row(storage, run_dir, job_id=found.id if found else None,
                               study=readers.parse_run_id(run_dir.name)["study"],
                               pack_version=found.pack_version if found else None,
                               created=found.finished if found else None)
                except (EngineError, OSError) as error:
                    log.warning("run_not_indexed", tenant=tenant, run_id=run_dir.name, error=type(error).__name__)
                    continue
                if row["attributes"].get("state") != "done":
                    continue
                rows[run_dir.name] = row
        connection.execute(scoped(sa.delete(run).where(run.c.run_id.not_in(list(rows))), tenant))
        for row in rows.values():
            _upsert(connection, row)
    return sorted(rows)


def _owners(done: Iterable[sa.Row]) -> dict[str, sa.Row]:
    """Each name a done job holds → that job; a job's own run id wins over another job's corner name."""
    done = list(done)
    owners = {name: each for each in done for name in held_names(each.run_id, each.corner)}
    owners.update({each.run_id: each for each in done})
    return owners


def _run_folders(storage: Storage, tenant: str, project_id: str) -> list[Path]:
    """The project's run folders, by study folder and name: folders (never links) whose name is a run id of the
    study folder they are in."""
    found = []
    for folder, entry in sorted(storage.entries(storage.results_dir(tenant, project_id)).items()):
        if not stat.S_ISDIR(entry.st_mode) or not _STUDY_FOLDER.fullmatch(folder):
            continue
        for name, run_entry in sorted(storage.entries(storage.results_dir(tenant, project_id, folder)).items()):
            parsed = readers.parse_run_id(name)
            if parsed and parsed["folder"] == folder and stat.S_ISDIR(run_entry.st_mode):
                try:
                    found.append(storage.run_dir(tenant, project_id, folder, name))
                except EngineError:          # not one safe path segment
                    continue
    return found


def _row(storage: Storage, run_dir: Path, *, job_id: str | None, study: str, pack_version: int | None,
         created: Any) -> dict[str, Any]:
    ids = storage.run_parts(run_dir)
    head = _json(readers.read_header(storage, run_dir))
    if pack_version is None:
        given = head.get("pack_version")
        valid = isinstance(given, int) and not isinstance(given, bool) and 1 <= given < 2**31
        pack_version = given if valid else UNKNOWN_VERSION
    row = {"tenant": ids.tenant, "run_id": ids.run_id, "project": ids.project, "job_id": job_id, "study": study,
           "corner": readers.parse_run_id(ids.run_id)["corner"], "pack_version": pack_version,
           "bytes": readers.run_bytes(storage, run_dir), "attributes": head,
           "created": created if created is not None else _created(head, ids.run_id)}
    row.update({column: _text(head.get(column), width) for column, width in _TEXT.items()})
    return row


def _upsert(connection: sa.Connection, row: dict[str, Any]) -> None:
    statement = pg_insert(run).values(**row)
    connection.execute(statement.on_conflict_do_update(
        index_elements=[run.c.tenant, run.c.run_id],
        set_={column: statement.excluded[column] for column in row if column not in ("tenant", "run_id")}))


def _created(head: dict[str, Any], run_id: str) -> datetime:
    """When a run with no job finished: the study's own `created` (ISO 8601; without a zone taken as UTC), else
    the minute in its run id."""
    try:
        created = datetime.fromisoformat(str(head.get("created")))
    except ValueError:
        return readers.parse_run_id(run_id)["started"].replace(tzinfo=UTC)
    return created if created.tzinfo is not None else created.replace(tzinfo=UTC)


def _text(value: Any, width: int) -> str | None:
    if value is None or value == "":
        return None
    return str(value).replace("\x00", "")[:width] or None


def _json(value: Any) -> Any:
    """A value PostgreSQL's JSON takes: no NUL character in a string, no NaN, nothing but JSON types."""
    if isinstance(value, dict):
        return {str(key).replace("\x00", ""): _json(each) for key, each in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(each) for each in value]
    if isinstance(value, str):
        return value.replace("\x00", "")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return str(value)
