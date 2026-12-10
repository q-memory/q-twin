"""Projects and their immutable pack versions."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SCHEMA = "engine"
SAFE_ID = "^[A-Za-z0-9._-]{1,128}$"


def upgrade() -> None:
    op.create_table(
        "project",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("tenant", sa.String(64), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("created_from", sa.String(128), nullable=False),
        sa.Column("current_version", sa.Integer),
        sa.Column("idempotency_key", sa.Text),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted", sa.DateTime(timezone=True)),
        sa.CheckConstraint(f"id ~ '{SAFE_ID}' AND id NOT IN ('.', '..')", name="project_id_safe"),
        schema=SCHEMA,
    )
    op.create_index("project_key", "project", ["tenant", "idempotency_key"], unique=True, schema=SCHEMA,
                    postgresql_where=sa.text("deleted IS NULL"))
    op.create_index("project_tenant_updated", "project", ["tenant", "updated"], schema=SCHEMA)

    op.create_table(
        "pack_version",
        sa.Column("project_id", sa.String(128), sa.ForeignKey(f"{SCHEMA}.project.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("n", sa.Integer, primary_key=True),
        sa.Column("files", JSONB, nullable=False),
        sa.Column("form_state", JSONB),
        sa.Column("validate", JSONB, nullable=False),
        sa.Column("worst_label", sa.String(32)),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("n >= 1", name="pack_version_n_positive"),
        schema=SCHEMA,
    )
    # A saved version never changes. Deleting a project still removes its versions.
    op.execute(f"""
        CREATE FUNCTION {SCHEMA}.pack_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'a saved pack version never changes';
        END $$
    """)
    op.execute(f"""
        CREATE TRIGGER pack_version_immutable BEFORE UPDATE ON {SCHEMA}.pack_version
        FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.pack_version_immutable()
    """)


def downgrade() -> None:
    op.drop_table("pack_version", schema=SCHEMA)
    op.execute(f"DROP FUNCTION {SCHEMA}.pack_version_immutable()")
    op.drop_table("project", schema=SCHEMA)
