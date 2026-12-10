"""Deleting a project (B§3.8, U-03): its versions, jobs, runs and files go, and the key it was created with is free.
Deleting a workspace (U-04) does the same for every project of the tenant, then removes `tenants/<tenant>/`.

Its jobs are cancelled by state first: a queued job is cancelled; a running job is asked to stop
(`cancel_requested`), which the worker obeys (J-05). The project is marked deleted in the same transaction, so from
then on it is not found, not listed, not counted, and its key is free. Everything no running job needs is removed
at once. A running job keeps its own row, the version it runs and the project's folder until it has stopped; then
the worker calls `purge_project` (or `purge_tenant`, which also covers a deleted workspace), which removes the rest.

Usage events (D-B-9, founder): a project delete keeps them, so deleting a project does not take back the run time the
workspace used; a workspace delete (an account deleted, ACC-07) removes them with everything else. A workspace delete
sets `workspace_deleted` on every project row of the tenant, deleted ones included; a row a running job keeps carries
it to the purge, which removes the usage events only then. A tenant whose last project was deleted one by one has no
such mark, and keeps them. The mark is in the database, so a worker that starts again purges the same way.

Every query goes through `engine.scope`: an id of another tenant is not found and nothing of it is touched.
"""
from __future__ import annotations

import sqlalchemy as sa
import structlog

from engine.errors import EngineError
from engine.scope import get_one, scoped
from engine.storage import Storage
from engine.tables import job, pack_version, project, run, usage_event
from engine.tenancy import EXAMPLES

log = structlog.get_logger("engine.deletion")


def delete_project(db: sa.Engine, storage: Storage, tenant: str, project_id: str) -> None:
    """Delete one of the tenant's projects; a 404 when it has none of that id, or it is already deleted."""
    with db.begin() as connection:
        get_one(connection, sa.select(project.c.id).where(project.c.id == project_id).with_for_update(), tenant)
        # Queued first: a job a worker claims meanwhile is running when this statement sees it, and is asked to stop.
        connection.execute(scoped(sa.update(job).where(job.c.project == project_id, job.c.state == "queued")
                                  .values(state="cancelled", finished=sa.func.now()), tenant))
        connection.execute(scoped(sa.update(job).where(job.c.project == project_id, job.c.state == "running")
                                  .values(cancel_requested=True), tenant))
        connection.execute(scoped(sa.update(project).where(project.c.id == project_id)
                                  .values(deleted=sa.func.now(), updated=sa.func.now()), tenant))
        removed_jobs, done = _remove_rows(connection, tenant, project_id)
    _remove_files(storage, tenant, project_id, removed_jobs, done)


def purge_project(db: sa.Engine, storage: Storage, tenant: str, project_id: str) -> bool:
    """Remove what a deleted project still holds and no running job needs. True when nothing of it is left.

    For the worker: call it when a job of a deleted project has stopped. A project that is not deleted is left
    alone (False); one that is gone already is fine (True).
    """
    with db.begin() as connection:
        held = connection.execute(scoped(
            sa.select(project.c.deleted).where(project.c.id == project_id).with_for_update(), tenant,
            deleted=True)).first()
        if held is not None and held.deleted is None:
            return False
        removed_jobs, done = _remove_rows(connection, tenant, project_id) if held is not None else ([], True)
    _remove_files(storage, tenant, project_id, removed_jobs, done)
    return done


def delete_tenant(db: sa.Engine, storage: Storage, tenant: str) -> None:
    """Delete everything of a workspace (U-04). Safe to repeat: a workspace with nothing left is fine, and what a
    running job still holds stays until `purge_tenant`. The caller refuses `_examples` (D-B-10, open)."""
    with db.begin() as connection:
        # Every project of the tenant is locked first, in one order: a project delete or a second workspace delete
        # waits for this one instead of deadlocking. Then jobs by state, queued first, as in `delete_project`.
        _locked_projects(connection, tenant)
        connection.execute(scoped(sa.update(job).where(job.c.state == "queued")
                                  .values(state="cancelled", finished=sa.func.now()), tenant))
        connection.execute(scoped(sa.update(job).where(job.c.state == "running").values(cancel_requested=True),
                                  tenant))
        connection.execute(scoped(sa.update(project).values(deleted=sa.func.coalesce(project.c.deleted, sa.func.now()),
                                                            updated=sa.func.now(), workspace_deleted=sa.func.now()),
                                  tenant, deleted=True))
        removed, _, everything = _remove_workspace_rows(connection, tenant, workspace=True)
    _remove_workspace_files(storage, tenant, removed, everything)


def purge_tenant(db: sa.Engine, storage: Storage, tenant: str) -> bool:
    """Remove what the tenant's deleted projects still hold and no running job needs. After a workspace delete
    (a project row marked `workspace_deleted`), once no project row is left, the rest of the workspace goes too: its
    run rows, its usage events and `tenants/<tenant>/`. True when no project row of the tenant is left.

    For the worker: call it when a job of a deleted project has stopped; it covers a deleted project and a deleted
    workspace alike. A live project of the tenant is left alone (False). `_examples` is never touched (False).
    """
    if tenant == EXAMPLES:
        return False
    with db.begin() as connection:
        removed, gone, everything = _remove_workspace_rows(connection, tenant, workspace=False)
    _remove_workspace_files(storage, tenant, removed, everything)
    return gone


def _locked_projects(connection: sa.Connection, tenant: str) -> list[sa.Row]:
    """Every project row of the tenant, deleted ones included, locked in id order."""
    return connection.execute(scoped(sa.select(project.c.id, project.c.deleted, project.c.workspace_deleted)
                                      .order_by(project.c.id).with_for_update(), tenant, deleted=True)).all()


def _remove_workspace_rows(connection: sa.Connection, tenant: str, workspace: bool
                           ) -> tuple[list[tuple[str, list[str], bool]], bool, bool]:
    """`_remove_rows` for each deleted project of the tenant. A deleted workspace (`workspace`, or a project row
    marked `workspace_deleted`) with no project row left loses its run rows that name no project too (the run index
    can be rebuilt from folders) and its usage events (D-B-9). Returns, for each deleted project, the removed job
    ids and whether all of it is gone; whether no project row is left; and whether nothing of the workspace is."""
    held = _locked_projects(connection, tenant)
    workspace = workspace or any(row.workspace_deleted is not None for row in held)
    removed = [(row.id, *_remove_rows(connection, tenant, row.id)) for row in held if row.deleted is not None]
    gone = len(removed) == len(held) and all(done for _, _, done in removed)
    everything = gone and workspace
    if everything:
        connection.execute(scoped(sa.delete(run), tenant))
        connection.execute(scoped(sa.delete(usage_event), tenant))
    return removed, gone, everything


def _remove_workspace_files(storage: Storage, tenant: str, removed: list[tuple[str, list[str], bool]],
                            everything: bool) -> None:
    """The removed jobs' folders, each project folder that is all gone and, when nothing is left, the workspace's
    folder at once (so its project folders are not removed one by one). Logged, never raised, as `_remove_files`."""
    for project_id, job_ids, done in removed:
        _remove_files(storage, tenant, project_id, job_ids, done and not everything)
    if everything:
        try:
            storage.remove_tenant(tenant)
        except (EngineError, OSError) as error:
            log.error("files_not_removed", tenant=tenant, error=type(error).__name__)


def _remove_rows(connection: sa.Connection, tenant: str, project_id: str) -> tuple[list[str], bool]:
    """Remove a deleted project's rows that no running job needs: its other jobs, its runs, the versions no running
    job runs, and, when nothing runs, the project itself. Returns the removed job ids and whether all is gone."""
    removed = connection.execute(scoped(
        sa.delete(job).where(job.c.project == project_id, job.c.state != "running").returning(job.c.id),
        tenant)).scalars().all()
    connection.execute(scoped(sa.delete(run).where(run.c.project == project_id), tenant))
    running = set(connection.execute(scoped(
        sa.select(job.c.pack_version).where(job.c.project == project_id), tenant)).scalars())
    # pack_version has no tenant: the project id is the tenant's, as the scoped reads above found it.
    connection.execute(sa.delete(pack_version).where(pack_version.c.project_id == project_id,
                                                     pack_version.c.n.not_in(running)))
    if running:
        return list(removed), False
    connection.execute(scoped(sa.delete(project).where(project.c.id == project_id), tenant, deleted=True))
    return list(removed), True


def _remove_files(storage: Storage, tenant: str, project_id: str, job_ids: list[str], everything: bool) -> None:
    """Remove the removed jobs' folders and, when all is gone, the project's folder. The rows are gone already, so
    a folder that cannot be removed (a link on the way, a disk error) is logged, never raised."""
    removals = [(storage.remove_job, (job_id,)) for job_id in job_ids]
    if everything:
        removals.append((storage.remove_project, (tenant, project_id)))
    for remove, args in removals:
        try:
            remove(*args)
        except (EngineError, OSError) as error:
            log.error("files_not_removed", tenant=tenant, project=project_id, error=type(error).__name__)
