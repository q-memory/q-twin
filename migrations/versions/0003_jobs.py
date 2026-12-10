"""Jobs, the run index, usage events and workers."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SCHEMA = "engine"
SAFE_ID = "^[A-Za-z0-9._-]{1,128}$"
CORNERS = "'nominal', 'weak', 'best', 'all'"


def _time(name: str, now: bool = True) -> sa.Column:
    if now:
        return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    op.create_table(
        "job",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("project", sa.String(128), nullable=False),
        sa.Column("pack_version", sa.Integer, nullable=False),
        sa.Column("idempotency_key", sa.Text),
        sa.Column("study", sa.String(16), nullable=False),
        sa.Column("corner", sa.String(16), nullable=False),
        sa.Column("seeds", sa.Integer, nullable=False),
        sa.Column("options", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("limits", JSONB, nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Float),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("worker_id", sa.String(128)),
        sa.Column("run_id", sa.String(128)),
        sa.Column("reason", sa.String(16)),
        sa.Column("log_tail", sa.Text),
        sa.Column("run_s", sa.Integer),
        _time("created"),
        _time("started", now=False),
        _time("finished", now=False),
        _time("changed"),
        sa.CheckConstraint(f"id ~ '{SAFE_ID}' AND id NOT IN ('.', '..')", name="job_id_safe"),
        sa.CheckConstraint("state IN ('queued', 'running', 'done', 'failed', 'cancelled')", name="job_state_known"),
        sa.CheckConstraint(f"corner IN ({CORNERS})", name="job_corner_known"),
        sa.CheckConstraint("reason IN ('pack_invalid', 'time_limit', 'memory', 'study_error', 'worker_lost')",
                           name="job_reason_known"),
        sa.CheckConstraint("seeds >= 1", name="job_seeds_positive"),
        sa.ForeignKeyConstraint(["project", "pack_version"],
                                [f"{SCHEMA}.pack_version.project_id", f"{SCHEMA}.pack_version.n"],
                                ondelete="CASCADE"),
        sa.UniqueConstraint("tenant", "idempotency_key", name="job_key"),
        schema=SCHEMA,
    )
    op.create_index("job_queue", "job", ["state", "created"], schema=SCHEMA)
    op.create_index("job_tenant_project_created", "job", ["tenant", "project", "created"], schema=SCHEMA)
    # `changed` follows every state change, whichever code makes it.
    op.execute(f"""
        CREATE FUNCTION {SCHEMA}.job_changed() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.state IS DISTINCT FROM OLD.state THEN
                NEW.changed := clock_timestamp();
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(f"""
        CREATE TRIGGER job_changed BEFORE UPDATE ON {SCHEMA}.job
        FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.job_changed()
    """)

    op.create_table(
        "run",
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
        sa.Column("bytes", sa.BigInteger, nullable=False, server_default="0"),
        _time("created"),
        sa.CheckConstraint(f"run_id ~ '{SAFE_ID}' AND run_id NOT IN ('.', '..')", name="run_run_id_safe"),
        sa.CheckConstraint(f"corner IN ({CORNERS})", name="run_corner_known"),
        schema=SCHEMA,
    )
    op.create_index("run_tenant_project_created", "run", ["tenant", "project", "created"], schema=SCHEMA)

    op.create_table(
        "usage_event",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("project", sa.String(128), nullable=False),
        sa.Column("job_id", sa.String(128), nullable=False),
        sa.Column("run_s", sa.Integer, nullable=False),
        _time("created"),
        schema=SCHEMA,
    )
    op.create_index("usage_event_tenant_created", "usage_event", ["tenant", "created"], schema=SCHEMA)

    op.create_table(
        "worker",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("job_id", sa.String(128)),
        _time("heartbeat"),
        _time("since"),
        sa.CheckConstraint("state IN ('idle', 'busy')", name="worker_state_known"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("worker", schema=SCHEMA)
    op.drop_table("usage_event", schema=SCHEMA)
    op.drop_table("run", schema=SCHEMA)
    op.drop_table("job", schema=SCHEMA)
    op.execute(f"DROP FUNCTION {SCHEMA}.job_changed()")
