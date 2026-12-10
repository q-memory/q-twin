"""`pack_version.idempotency_key`: the key a version was saved with (K-07).

A repeated key returns the first answer and saves nothing. A key is unique within a tenant (BACKEND.md §3 rules);
the save looks it up across the tenant's projects that are not deleted, and this index keeps one project from
holding it twice when two saves with one key arrive at once. A save that was not `ok` stores nothing, so its key
stays free. Null for a version the operator's command or an example wrote.
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

SCHEMA = "engine"


def upgrade() -> None:
    op.add_column("pack_version", sa.Column("idempotency_key", sa.Text), schema=SCHEMA)
    op.create_index("pack_version_key", "pack_version", ["project_id", "idempotency_key"], unique=True,
                    schema=SCHEMA, postgresql_where=sa.text("idempotency_key IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("pack_version_key", "pack_version", schema=SCHEMA)
    op.drop_column("pack_version", "idempotency_key", schema=SCHEMA)
