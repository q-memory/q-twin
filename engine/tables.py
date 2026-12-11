"""The tables of workflow data, in schema `engine`. The migrations in migrations/versions/ make the same tables.

Every query on these tables goes through `engine.scope`, which filters it by tenant.
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from engine.db import metadata

# An id the engine issues (project, job, run) is safe as one URL path segment and as one folder name.
SAFE_ID = "^[A-Za-z0-9._-]{1,128}$"
CORNERS = ("nominal", "weak", "best", "all")
JOB_STATES = ("queued", "running", "done", "failed", "cancelled")
FAILURE_REASONS = ("pack_invalid", "time_limit", "memory", "study_error", "worker_lost")
WORKER_STATES = ("idle", "busy")


def safe_id(table: str, column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"{column} ~ '{SAFE_ID}' AND {column} NOT IN ('.', '..')",
                              name=f"{table}_{column}_safe")


def one_of(table: str, column: str, values: tuple[str, ...]) -> sa.CheckConstraint:
    listed = ", ".join(f"'{value}'" for value in values)
    return sa.CheckConstraint(f"{column} IN ({listed})", name=f"{table}_{column}_known")


def _time(name: str, **options) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **options)


def _now(name: str) -> sa.Column:
    return _time(name, nullable=False, server_default=sa.func.now())


project = sa.Table(
    "project", metadata,
    sa.Column("id", sa.String(128), primary_key=True),
    sa.Column("tenant", sa.String(64), nullable=False),
    sa.Column("name", sa.String(64), nullable=False),
    sa.Column("created_from", sa.String(128), nullable=False),
    sa.Column("current_version", sa.Integer),
    # The key it was created with. Null for a project made by the operator's command.
    sa.Column("idempotency_key", sa.Text),
    _now("created"),
    _now("updated"),
    _time("deleted"),
    # Set on every row of the tenant by a workspace delete (U-04); the worker's purge reads it (D-B-9).
    _time("workspace_deleted"),
    safe_id("project", "id"),
    # Deleting a project frees its key.
    sa.Index("project_key", "tenant", "idempotency_key", unique=True, postgresql_where=sa.text("deleted IS NULL")),
    sa.Index("project_tenant_updated", "tenant", "updated"),
)

# Immutable: a migration trigger refuses every UPDATE. A row goes only when its project is removed.
pack_version = sa.Table(
    "pack_version", metadata,
    sa.Column("project_id", sa.String(128), sa.ForeignKey("project.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("n", sa.Integer, primary_key=True),
    sa.Column("files", JSONB, nullable=False),        # {readme, design, pdk, profile, bench, gates}: six texts
    sa.Column("form_state", JSONB),                   # the builder's own JSON; the engine never reads it
    sa.Column("validate", JSONB, nullable=False),     # the answer of validate, as it was given
    sa.Column("worst_label", sa.String(32)),
    # The key it was saved with, unique within the project (the save looks it up across the tenant). Null for a
    # version the operator's command or an example wrote.
    sa.Column("idempotency_key", sa.Text),
    _now("created"),
    sa.CheckConstraint("n >= 1", name="pack_version_n_positive"),
    sa.Index("pack_version_key", "project_id", "idempotency_key", unique=True,
             postgresql_where=sa.text("idempotency_key IS NOT NULL")),
)

job = sa.Table(
    "job", metadata,
    sa.Column("id", sa.String(128), primary_key=True),
    sa.Column("tenant", sa.String(64), nullable=False),
    sa.Column("project", sa.String(128), nullable=False),
    sa.Column("pack_version", sa.Integer, nullable=False),
    sa.Column("idempotency_key", sa.Text),            # null for a job the operator's command queued
    sa.Column("study", sa.String(16), nullable=False),
    sa.Column("corner", sa.String(16), nullable=False),
    sa.Column("seeds", sa.Integer, nullable=False),
    sa.Column("options", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("limits", JSONB, nullable=False),       # {run_max_s}
    sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
    sa.Column("progress", sa.Float),
    sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("worker_id", sa.String(128)),
    sa.Column("run_id", sa.String(128)),
    sa.Column("reason", sa.String(16)),
    sa.Column("log_tail", sa.Text),
    sa.Column("run_s", sa.Integer),
    # What the engine estimated when the job was queued, in seconds (BUG-B01); null without constants for it.
    sa.Column("estimate_s", sa.Float),
    # S-8 only: the other packs it compares, [{project, version}], all of the job's tenant (D-B-5). Null otherwise.
    sa.Column("compare", JSONB),
    sa.Column("first_position", sa.Integer),          # what the create call answered; a repeated key returns it
    _now("created"),
    _time("started"),
    _time("finished"),
    # A migration trigger writes it whenever `state` changes.
    _now("changed"),
    safe_id("job", "id"),
    one_of("job", "state", JOB_STATES),
    one_of("job", "corner", CORNERS),
    one_of("job", "reason", FAILURE_REASONS),
    sa.CheckConstraint("seeds >= 1", name="job_seeds_positive"),
    sa.ForeignKeyConstraint(["project", "pack_version"], ["pack_version.project_id", "pack_version.n"],
                            ondelete="CASCADE"),
    sa.UniqueConstraint("tenant", "idempotency_key", name="job_key"),
    sa.Index("job_queue", "state", "created"),
    sa.Index("job_tenant_project_created", "tenant", "project", "created"),
)

# An index over the run folders, which remain the record: it can be rebuilt from them.
run = sa.Table(
    "run", metadata,
    sa.Column("tenant", sa.String(64), primary_key=True),
    sa.Column("run_id", sa.String(128), primary_key=True),
    sa.Column("project", sa.String(128), nullable=False),
    sa.Column("job_id", sa.String(128)),
    sa.Column("study", sa.String(16), nullable=False),
    sa.Column("corner", sa.String(16), nullable=False),
    sa.Column("pack_version", sa.Integer, nullable=False),
    sa.Column("source_id", sa.String(128)),
    sa.Column("source_version", sa.String(128)),
    sa.Column("source_commit", sa.String(64)),
    sa.Column("calibration_method", sa.String(64)),
    sa.Column("verdict", sa.String(16)),
    sa.Column("evidence_label", sa.String(32)),
    sa.Column("bytes", sa.BigInteger, nullable=False, server_default="0"),   # the run folder's total
    _now("created"),
    # The root attributes of `results.h5` as the readers give them (the run header), so a list opens no file.
    sa.Column("attributes", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    safe_id("run", "run_id"),
    one_of("run", "corner", CORNERS),
    sa.Index("run_tenant_project_created", "tenant", "project", "created"),
)

usage_event = sa.Table(
    "usage_event", metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("tenant", sa.String(64), nullable=False),
    sa.Column("project", sa.String(128), nullable=False),
    sa.Column("job_id", sa.String(128), nullable=False),
    sa.Column("run_s", sa.Integer, nullable=False),
    _now("created"),
    sa.Index("usage_event_tenant_created", "tenant", "created"),
)

worker = sa.Table(
    "worker", metadata,
    sa.Column("id", sa.String(128), primary_key=True),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("job_id", sa.String(128)),
    _now("heartbeat"),
    _now("since"),                                    # when it took its present state
    one_of("worker", "state", WORKER_STATES),
)
