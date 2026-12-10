"""`project.workspace_deleted`: set on every project row of a tenant when its workspace is deleted (U-04, D-B-9).

A row that a running job keeps after the delete carries it until the worker's purge removes the row, so the
purge knows the workspace was deleted (and removes its usage events), even after the worker starts again.
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SCHEMA = "engine"


def upgrade() -> None:
    op.add_column("project", sa.Column("workspace_deleted", sa.DateTime(timezone=True)), schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("project", "workspace_deleted", schema=SCHEMA)
