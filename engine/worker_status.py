"""What the workers are doing and which are alive, read from the `worker` table for the operator.

Each worker keeps one row in `worker`: its id, `idle` or `busy`, the job it holds, `since` (when it took its
present state) and `heartbeat` (when it was last heard from). The worker writes the row; this module only reads it.

Alive
    A worker is alive while its last heartbeat is less than the lost-worker timeout old (`QTWIN_WORKER_LOST_S`,
    at least twice `QTWIN_WORKER_HEARTBEAT_S`). Both sides use the database's clock: the worker writes
    `heartbeat = now()` and the age is measured against `now()`, so the clocks of the containers do not matter.
    A worker that is not alive is lost; the same test finds the running jobs to end as `worker_lost`.

The workers are not a tenant's data: the table has no tenant, and nothing read here names a tenant or a project.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from engine.tables import worker


def alive(lost_s: int) -> sa.ColumnElement[bool]:
    """True for a worker heard from within the last `lost_s` seconds, by the database's clock."""
    return worker.c.heartbeat > sa.func.now() - sa.literal(timedelta(seconds=lost_s), sa.Interval)


def alive_count(connection: sa.Connection, lost_s: int) -> int:
    """How many workers are alive."""
    return connection.execute(sa.select(sa.func.count()).select_from(worker).where(alive(lost_s))).scalar_one()


def utc_text(moment: datetime) -> str:
    """A time as ISO 8601 in UTC, with its zone."""
    return moment.astimezone(UTC).isoformat()


def listing(connection: sa.Connection) -> list[dict]:
    """Every worker row, by id: `{id, state, job_id, since}`. A silent worker is listed too, until
    a live worker's sweep deletes its row once it counts as lost (`engine.worker.Worker.sweep`)."""
    rows = connection.execute(sa.select(worker.c.id, worker.c.state, worker.c.job_id, worker.c.since)
                              .order_by(worker.c.id))
    return [{"id": row.id, "state": row.state, "job_id": row.job_id, "since": utc_text(row.since)} for row in rows]
