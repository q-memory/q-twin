"""The job calls (B§3.4): queue a job, list the tenant's jobs, read one, cancel one.

    POST /v1/jobs                    201 {job_id, state: "queued", position}
    GET  /v1/jobs                    the tenant's jobs, newest first by `created`; filters project, state, changed_since
    GET  /v1/jobs/{job_id}           the job object
    POST /v1/jobs/{job_id}/cancel    the job object; 409 `finished` when it has already ended

Queueing checks the request before it reads anything: `seeds`, `limits.run_max_s`, `pack_version` and each
`compare.<i>.version` whole numbers from 1 to 2³¹−1 (a version number outside that is a 400, as on
`GET …/versions/{n}`), a study the registry lists and a corner it runs (S-7 and S-8 run one corner at a time, so
`all` is refused for them), each a 400.
Then, in one transaction, the project is locked `FOR SHARE` (a project delete waits, or has already hidden it) and
the version is read: an unknown, deleted or other tenant's project or version answers 404 exactly as one that never
existed. The version's stored `validate` says whether the study is ready (K-07); when it is not, the answer is 422
`study_not_ready` with `details` naming what the pack lacks, read again from the version's files through the registry
(`Readiness.problems`, which `validate` does not store). S-6 is not available yet (D-B-4): 422 for every pack. A
repeated `idempotency_key` returns the first job and queues nothing: its answer is `{job_id, state: "queued",
position}`, the position the job holds now while it waits, else the one the first answer gave.

S-8 (D-B-5) compares the job's own version with the other packs the body names in `compare`, `[{project, version}]`,
each a version of a project of the job's own tenant (404 otherwise, revealing nothing); a pack named twice is a 400,
and so is a `compare` list, an empty one included, with any other study (null is the same as none sent).
They are stored on the job, in that order. `compare` is a placeholder until the contract names it (W-01).

The job object is B§3.4's, plus `compare` (null but for S-8) and `cancel_requested` (true once a cancel reached
the job while it ran, so web can show it is being stopped). `position` is the job's place in the whole queue
(`engine.queue`, 1 is next) while it waits, else null; one `positions` query serves a whole list. `run_s` is the
time since it started while it runs, then what the worker wrote; `eta_s` is estimated from `progress` and `run_s`
while it runs, else null. `run_id` is shown as the job holds it: from the start of the study to its end (J-07).

Cancel locks the job's row, so a claim cannot take it meanwhile (a claim skips a locked row; one that took it first
has committed by the time the lock is granted): a queued job becomes `cancelled` at once with `finished` set and
`started` null; a running job gets `cancel_requested`, which its worker obeys (J-05); a finished one answers 409.

Every query goes through `engine.scope` joined to the job's project, so another tenant's job and a deleted project's
job answer 404 and are never listed. `_examples` is read-only: queueing or cancelling under it is a 400.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

import sqlalchemy as sa
import yaml
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert

from engine import queue
from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.tables import CORNERS, JOB_STATES, job, pack_version
from engine.tables import project as projects
from engine.tenancy import TenantField, TenantQuery, writable
from qmemory_sim.packs import PackTextsRefused, load_pack_texts
from studies import registry

router = APIRouter()

#: A job id: the prefix and a random UUID, safe as one path segment (`tables.SAFE_ID`).
ID_PREFIX = "j_"
ALL = "all"
#: The studies whose command line refuses `--corner all` (J-10); a test keeps this equal to the study modules.
ONE_CORNER_STUDIES = ("S-7", "S-8")
#: The one study that compares packs; only it takes `compare`.
COMPARING_STUDY = "S-8"
#: The most packs `compare` may name beside the job's own. Placeholder: no decision names a number.
MAX_COMPARED = 15
#: The largest value an integer column holds.
INT_MAX = 2**31 - 1
WAITING, RUNNING = "queued", "running"
FINISHED = ("done", "failed", "cancelled")

Whole = Annotated[int, Field(ge=1, le=INT_MAX)]


class Limits(BaseModel):
    run_max_s: Whole


class Compared(BaseModel):
    project: str
    version: Whole


class NewJob(BaseModel):
    tenant: TenantField
    project: str
    pack_version: Whole                   # as on GET …/versions/{n}: outside 1 to 2³¹−1 is a 400, not a 404
    idempotency_key: str = Field(min_length=1, max_length=128)
    study: str
    corner: str
    seeds: Whole
    options: dict[str, Any] = Field(default_factory=dict)
    limits: Limits
    compare: list[Compared] | None = Field(default=None, max_length=MAX_COMPARED)


class Cancel(BaseModel):
    tenant: TenantField


def _db(request: Request) -> sa.Engine:
    return request.app.state.db


def _time(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _bad(path: str, message: str) -> EngineError:
    return EngineError(400, "bad_request", message, [{"file": "request", "path": path, "message": message}])


def _not_found() -> EngineError:
    return EngineError(404, "not_found", "Not found")


# ---------- the job object

# While a job runs, `run_s` is the time since it started, on the database's clock; then the worker's figure.
_RUN_S = sa.case(
    (job.c.state == RUNNING,
     sa.cast(sa.func.greatest(0, sa.func.round(sa.extract("epoch", sa.func.now() - job.c.started))), sa.Integer)),
    else_=job.c.run_s)


def _jobs() -> sa.Select:
    """The job rows of projects that are not deleted (`scoped` leaves deleted projects out)."""
    return (sa.select(*job.c, _RUN_S.label("run_time"))
            .select_from(job.join(projects, projects.c.id == job.c.project)))


def _shown(row: sa.Row, position: int | None) -> dict[str, Any]:
    run_s, progress = row.run_time, row.progress
    eta_s = (round(run_s * (1 - progress) / progress)
             if row.state == RUNNING and run_s is not None and progress is not None and 0 < progress < 1 else None)
    return {"job_id": row.id, "tenant": row.tenant, "project": row.project, "study": row.study, "corner": row.corner,
            "seeds": row.seeds, "pack_version": row.pack_version, "state": row.state,
            "position": position if row.state == WAITING else None, "progress": progress, "eta_s": eta_s,
            "run_s": run_s, "run_id": row.run_id, "reason": row.reason, "log_tail": row.log_tail,
            "created": _time(row.created), "started": _time(row.started), "finished": _time(row.finished),
            "compare": row.compare, "cancel_requested": row.cancel_requested}


def _one(connection: sa.Connection, tenant: str, job_id: str) -> dict[str, Any]:
    row = get_one(connection, _jobs().where(job.c.id == job_id), tenant)
    return _shown(row, queue.position(connection, tenant, row.id) if row.state == WAITING else None)


# ---------- queueing


def _study(study_id: str) -> registry.Study:
    try:
        return registry.study(study_id)
    except KeyError:
        known = ", ".join(s.id for s in registry.STUDIES)
        raise _bad("study", f"study must be one of {known}") from None


def _check_corner(study: registry.Study, corner: str) -> None:
    if corner not in CORNERS:
        raise _bad("corner", f"corner must be one of {', '.join(CORNERS)}")
    if corner == ALL and study.id in ONE_CORNER_STUDIES:
        raise _bad("corner", f"{study.id} runs one corner at a time: choose nominal, weak or best")


def _packs(body: NewJob, study: registry.Study) -> list[tuple[str, int]]:
    """The packs the job reads, `(project, version)`, its own first: for S-8 the ones `compare` names follow."""
    own = (body.project, body.pack_version)
    if study.id != COMPARING_STUDY:
        if body.compare is not None:          # a list, an empty one included; null is the same as none sent
            raise _bad("compare", f"compare goes only with {COMPARING_STUDY}")
        return [own]
    if not body.compare:
        raise _bad("compare", f"{COMPARING_STUDY} compares two or more packs: name the others in compare")
    packs = [own]
    for i, item in enumerate(body.compare):
        pack = (item.project, item.version)
        if pack in packs:
            raise _bad(f"compare.{i}", "This version of this project is named twice")
        packs.append(pack)
    return packs


def _lock_projects(connection: sa.Connection, tenant: str, project_ids: set[str]) -> None:
    """Lock the tenant's projects `FOR SHARE`, in one order, or a 404 when one is not the tenant's or is deleted."""
    wanted = sorted(project_ids)
    found = connection.execute(scoped(
        sa.select(projects.c.id).where(projects.c.id.in_(wanted)).order_by(projects.c.id).with_for_update(read=True),
        tenant)).scalars().all()
    if len(found) != len(wanted):
        raise _not_found()


def _validate(connection: sa.Connection, tenant: str, project_id: str, n: int) -> dict[str, Any]:
    """A saved version's stored `validate`, or a 404."""
    return get_one(connection, sa.select(pack_version.c.validate).select_from(projects.join(pack_version))
                   .where(projects.c.id == project_id, pack_version.c.n == n), tenant).validate


def _modes(connection: sa.Connection, tenant: str, project_id: str, n: int) -> int:
    """The modes of a saved version's design; 0 when it names none (validate refuses such a pack anyway)."""
    files = get_one(connection, sa.select(pack_version.c.files).select_from(projects.join(pack_version))
                    .where(projects.c.id == project_id, pack_version.c.n == n), tenant).files
    try:
        modes = yaml.safe_load(files.get("design", "")).get("modes")
    except (yaml.YAMLError, AttributeError):
        return 0
    return modes if isinstance(modes, int) else 0


def _check_ceilings(body: NewJob, settings) -> None:
    """The engine's own ceilings (G-09); web's plans stay below them."""
    if body.options:
        raise _bad("options", "options must be empty: the contract names no option yet")
    if body.seeds > settings.max_seeds:
        raise _bad("seeds", f"seeds is over this engine's ceiling of {settings.max_seeds}")
    if body.limits.run_max_s > settings.max_run_s:
        raise _bad("limits.run_max_s", f"limits.run_max_s is over this engine's ceiling of {settings.max_run_s} s")


def _check_open_jobs(connection: sa.Connection, tenant: str, settings) -> None:
    held = connection.execute(scoped(sa.select(sa.func.count()).select_from(job)
                                     .where(job.c.state.in_((WAITING, RUNNING))), tenant, deleted=True)).scalar_one()
    if held >= settings.max_jobs:
        raise EngineError(409, "conflict", f"This workspace has {held} jobs waiting or running; "
                                           f"this engine holds at most {settings.max_jobs}")


def _not_ready(study: registry.Study, n: int, details: list[dict[str, str]]) -> EngineError:
    first = details[0]["message"]
    more = f" (and {len(details) - 1} more)" if len(details) > 1 else ""
    return EngineError(422, "study_not_ready", f"{study.id} is not ready for version {n}: {first}{more}", details)


def _check_ready(connection: sa.Connection, tenant: str, study: registry.Study, project_id: str, n: int,
                 validate: dict[str, Any]) -> None:
    """Nothing when the stored `validate` says the study is ready; else a 422 naming what the pack lacks."""
    if not study.available:
        raise _not_ready(study, n, [{"file": "request", "path": "study",
                                     "message": f"{study.id} {study.name} is not available yet"}])
    entry = (validate.get("studies") or {}).get(study.id) or {}
    if entry.get("ready"):
        return
    files = get_one(connection, sa.select(pack_version.c.files).select_from(projects.join(pack_version))
                    .where(projects.c.id == project_id, pack_version.c.n == n), tenant).files
    details: list[dict[str, str]] = []
    try:
        loaded = load_pack_texts(files)
    except PackTextsRefused:
        loaded = None
    if loaded is not None and loaded.pack is not None and not loaded.errors:
        details = [problem.as_dict() for problem in registry.readiness(loaded.pack)[study.id].problems]
    if not details:       # the registry has changed since the version was saved: what was stored
        details = [{"file": f"{key.split('.', 1)[0]}.yaml", "path": key.split(".", 1)[-1],
                    "message": f"{study.id} needs {key}"} for key in entry.get("missing", [])]
    raise _not_ready(study, n, details or [{"file": "request", "path": "study",
                                            "message": f"{study.id} cannot run on this version"}])


def _first_answer(connection: sa.Connection, tenant: str, key: str) -> dict[str, Any] | None:
    """The answer to the job queued with this key, if any, of a project that is not deleted."""
    found = connection.execute(scoped(
        sa.select(job.c.id, job.c.state, job.c.first_position).select_from(job.join(projects, projects.c.id == job.c.project))
        .where(job.c.idempotency_key == key), tenant)).first()
    if found is None:
        return None
    position = queue.position(connection, tenant, found.id) if found.state == WAITING else None
    return {"job_id": found.id, "state": WAITING, "position": position if position is not None else found.first_position}


@router.post("/jobs", status_code=201)
def create_job(body: NewJob, request: Request) -> dict[str, Any]:
    """Queue a job. A repeated key returns the first answer and queues nothing."""
    tenant = writable(body.tenant)
    with _db(request).connect() as connection:
        first = _first_answer(connection, tenant, body.idempotency_key)
    if first is not None:
        return first
    study = _study(body.study)
    _check_corner(study, body.corner)
    settings = request.app.state.settings
    _check_ceilings(body, settings)
    packs = _packs(body, study)
    with _db(request).begin() as connection:
        _lock_projects(connection, tenant, {project_id for project_id, _ in packs})
        validates = [_validate(connection, tenant, project_id, n) for project_id, n in packs]
        modes = {}
        for project_id, n in packs:
            modes[project_id, n] = _modes(connection, tenant, project_id, n)
            if modes[project_id, n] > settings.max_modes:
                raise _bad("pack_version", f"the pack of {project_id} version {n} has more modes than this "
                                           f"engine's ceiling of {settings.max_modes}")
        _check_open_jobs(connection, tenant, settings)
        _check_ready(connection, tenant, study, body.project, body.pack_version, validates[0])
        job_id = ID_PREFIX + uuid.uuid4().hex
        compare = [{"project": p, "version": n} for p, n in packs[1:]] if study.id == COMPARING_STUDY else None
        # Two requests with one key at once: the unique key lets one in; the other reads what it queued.
        made = connection.execute(
            insert(job).values(id=job_id, tenant=tenant, project=body.project, pack_version=body.pack_version,
                               idempotency_key=body.idempotency_key, study=study.id, corner=body.corner,
                               seeds=body.seeds, options=body.options, limits={"run_max_s": body.limits.run_max_s},
                               compare=sa.null() if compare is None else compare,
                               estimate_s=registry.job_seconds(study.id, modes[body.project, body.pack_version],
                                                               body.seeds, body.corner, cores=settings.worker_cores,
                                                               host_factor=settings.host_factor))
            .on_conflict_do_nothing(constraint="job_key").returning(job.c.id)).scalar()
        if made is None:
            first = _first_answer(connection, tenant, body.idempotency_key)
            if first is None:     # the key's job is of a project deleted since
                raise EngineError(409, "conflict", "This idempotency_key was used by a job that is gone")
            return first
        position = queue.position(connection, tenant, job_id)
        connection.execute(scoped(job.update().where(job.c.id == job_id).values(first_position=position), tenant))
    return {"job_id": job_id, "state": WAITING, "position": position}


# ---------- reading


@router.get("/jobs")
def list_jobs(tenant: TenantQuery, request: Request, project: str | None = None, state: str | None = None,
              changed_since: datetime | None = None) -> list[dict[str, Any]]:
    """The tenant's jobs, newest first by `created`. `changed_since` keeps the jobs created, started or finished
    at or after that time, and every job still queued or running."""
    statement = _jobs()
    if project is not None:
        statement = statement.where(job.c.project == project)
    if state is not None:
        if state not in JOB_STATES:
            raise _bad("state", f"state must be one of {', '.join(JOB_STATES)}")
        statement = statement.where(job.c.state == state)
    if changed_since is not None:
        since = changed_since if changed_since.tzinfo is not None else changed_since.replace(tzinfo=UTC)
        statement = statement.where(sa.or_(job.c.created >= since, job.c.started >= since, job.c.finished >= since,
                                           job.c.state.in_((WAITING, RUNNING))))
    with _db(request).connect() as connection:
        rows = connection.execute(scoped(statement.order_by(job.c.created.desc(), job.c.id.desc()), tenant)).all()
        places = queue.positions(connection, tenant, [row.id for row in rows if row.state == WAITING])
    return [_shown(row, places.get(row.id)) for row in rows]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, tenant: TenantQuery, request: Request) -> dict[str, Any]:
    with _db(request).connect() as connection:
        return _one(connection, tenant, job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, body: Cancel, request: Request) -> dict[str, Any]:
    """Queued: `cancelled` at once. Running: `cancel_requested`, for its worker. Finished: 409."""
    tenant = writable(body.tenant)
    with _db(request).begin() as connection:
        found = get_one(connection, sa.select(job.c.state).select_from(job.join(projects, projects.c.id == job.c.project))
                        .where(job.c.id == job_id).with_for_update(of=job), tenant)
        if found.state in FINISHED:
            raise EngineError(409, "finished", "The job has already finished")
        if found.state == WAITING:
            connection.execute(scoped(job.update().where(job.c.id == job_id, job.c.state == WAITING)
                                      .values(state="cancelled", finished=sa.func.now()), tenant))
        else:
            connection.execute(scoped(job.update().where(job.c.id == job_id, job.c.state == RUNNING)
                                      .values(cancel_requested=True), tenant))
        return _one(connection, tenant, job_id)
