"""The job queue: a worker claims the next job, and a tenant asks where its job stands.

The queue is the `job` table. It is the one place in the engine that reads every tenant's rows at once, because
the order of the queue depends on all of them. Nothing it returns to a caller about a tenant's jobs names or
describes another tenant's job: `positions` answers only for the asking tenant's own job ids, and only with a
number. `claim` returns the claimed job to the worker, which is internal and never answers a tenant.

Which jobs wait
    A job waits while its `state` is `queued` and `cancel_requested` is false. A queued job with
    `cancel_requested` is never claimed, holds no place and has no position (the job calls set such a job to
    `cancelled` at once). A job in any other state is not in the queue.

Which tenants are running
    A tenant is running when at least one of its jobs has `state = running`, whichever worker holds it and
    whether or not `cancel_requested` is set on it: the job holds a slot until its worker ends it. Only
    `running` counts; `done`, `failed` and `cancelled` jobs do not. Each tenant is counted on its own.

The fair order (D-B-6: oldest first, but a tenant with a job running waits while another tenant's job is queued)
    The next job is the oldest waiting job of a tenant that is not running. When every tenant with a waiting job
    is running, it is the oldest waiting job. "Oldest" is by `created`, then by `id`, so the order is total.

    Played forward claim by claim, with no job ending and none arriving, this gives one fixed order:
      1. the oldest waiting job of each tenant that is not running, oldest of those first;
      2. then every other waiting job, oldest first.
    A claimed job makes its tenant running, which moves nothing else, so each claim takes place 1 and moves
    every other job up by one. That order is what `position` numbers.

Position
    A waiting job's place in that order over the whole queue, every tenant's jobs included: 1 is the next job
    claimed. A job that is not waiting has no position (None). A position can grow: a job of a tenant that was
    not running jumps ahead of every second job, and a tenant whose last running job ends moves its oldest
    waiting job ahead too.

Claiming
    `claim` locks the next job with `SELECT … FOR UPDATE SKIP LOCKED` and writes `state = running`, `started`
    and the worker id in the caller's transaction. Claims are taken one at a time, under a transaction-level
    advisory lock: without it, two workers claiming at once would both see a tenant as not running and could
    both take one of its jobs while another tenant's job waits. The lock is held until the caller's
    transaction ends, so a worker commits its claim at once and does its slow work in a later transaction.
    `SKIP LOCKED` still steps over a queued job whose row another transaction holds (a cancel being written),
    so a claim never waits on one.
"""
from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa

from engine.tables import job
from engine.tenancy import valid_tenant

# The key of the advisory lock that lets one claim through at a time ("qtwinjob" read as eight bytes).
CLAIM_LOCK = 0x7174_7769_6E6A_6F62

_waiting = sa.and_(job.c.state == "queued", job.c.cancel_requested.is_(False))


def _tenant_running(table: sa.FromClause) -> sa.ColumnElement[bool]:
    """Whether the row's tenant has a job running. An alias of `job` is read, so the inner query is not
    correlated to the outer one."""
    running = job.alias("running")
    return table.c.tenant.in_(sa.select(running.c.tenant).where(running.c.state == "running"))


def claim(connection: sa.Connection, worker_id: str) -> sa.Row | None:
    """Claim the next job in the fair order for this worker, or None when no job waits.

    The job is set `running` with `started` and `worker_id` in the caller's transaction; the row is returned
    with every column of `job`, after the change. Commit at once: the claim lock is held until then.
    """
    connection.execute(sa.select(sa.func.pg_advisory_xact_lock(CLAIM_LOCK)))
    job_id = connection.execute(
        sa.select(job.c.id)
        .where(_waiting)
        .order_by(_tenant_running(job), job.c.created, job.c.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if job_id is None:
        return None
    return connection.execute(
        job.update()
        .where(job.c.id == job_id, _waiting)
        .values(state="running", started=sa.func.now(), worker_id=worker_id)
        .returning(*job.c)
    ).one()


def _ranked() -> sa.Subquery:
    """Every waiting job with its position in the fair order (see the module's text)."""
    first_of_tenant = sa.func.row_number().over(partition_by=job.c.tenant, order_by=(job.c.created, job.c.id)) == 1
    later = sa.not_(sa.and_(first_of_tenant, sa.not_(_tenant_running(job))))
    waiting = sa.select(job.c.id, job.c.tenant, job.c.created, later.label("later")).where(_waiting).subquery()
    place = sa.func.row_number().over(order_by=(waiting.c.later, waiting.c.created, waiting.c.id))
    return sa.select(waiting.c.id, waiting.c.tenant, place.label("position")).subquery("ranked")


def positions(connection: sa.Connection, tenant: str, job_ids: Iterable[str]) -> dict[str, int]:
    """The position of each of the tenant's waiting jobs among `job_ids`, in one query.

    A job that is not waiting, does not exist or is another tenant's is left out, so the caller shows None.
    """
    tenant = valid_tenant(tenant)
    wanted = list(dict.fromkeys(job_ids))
    if not wanted:
        return {}
    ranked = _ranked()
    rows = connection.execute(
        sa.select(ranked.c.id, ranked.c.position).where(ranked.c.tenant == tenant, ranked.c.id.in_(wanted)))
    return {row.id: row.position for row in rows}


def position(connection: sa.Connection, tenant: str, job_id: str) -> int | None:
    """The position of one of the tenant's jobs: 1 is next, None when it is not waiting."""
    return positions(connection, tenant, [job_id]).get(job_id)


def queue_length(connection: sa.Connection) -> int:
    """How many jobs wait, over every tenant."""
    return connection.execute(sa.select(sa.func.count()).select_from(job).where(_waiting)).scalar_one()
